"""Filament reel lifecycle services.

These functions are independent of HTTP so that a future, authorized RFID or printer
integration can call the same workflows with its own ``source`` value. Every mutation runs
in one transaction, locks the rows it changes and re-validates them under the lock.
"""

import secrets
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import APIException, NotFound, ValidationError

from stock.models import StockItem, StockLocation

from .models import (
    CODE_ALPHABET,
    CODE_LENGTH,
    FilamentReel,
    Kind,
    LowAlertDismissal,
    ReelEvent,
    ReelRetirement,
    RemainingReading,
    RetirementReversal,
)
from .scope import spool_part_ids, unit_key
from .stock_hooks import plugin_operation

CODE_ATTEMPTS = 20
FRACTION_PLACES = Decimal("0.00001")


class ReelConflict(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = "The stock changed since it was loaded. Refresh and try again."
    default_code = "conflict"


def num(value):
    if value is None:
        return None
    value = Decimal(value)
    return format(value.normalize(), "f") if value else "0"


def user_name(user):
    return getattr(user, "username", "") or ""


def normalize_code(value):
    """Trim and uppercase an ASCII reel ID. Returns None if it can never be valid."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value.isascii():
        return None
    value = value.upper()
    if len(value) != CODE_LENGTH or any(char not in CODE_ALPHABET for char in value):
        return None
    return value


def generate_code():
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def parse_decimal(value, field):
    try:
        result = Decimal(str(value).strip())
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError({field: "Enter a number."})
    if not result.is_finite():
        raise ValidationError({field: "Enter a number."})
    return result


def require_text(value, field, message="Enter a reason."):
    value = (value or "").strip() if isinstance(value, str) else ""
    if not value:
        raise ValidationError({field: message})
    return value


def lock_item(pk):
    if pk is None:
        return None
    return StockItem.objects.select_for_update(of=("self",)).select_related("part", "location").filter(pk=pk).first()


def lock_reel(code):
    canonical = normalize_code(code)
    reel = FilamentReel.objects.select_for_update().filter(code=canonical).first() if canonical else None
    if reel is None:
        raise NotFound("No filament reel has that ID.")
    return reel


def in_stock(item):
    return item is not None and StockItem.objects.filter(StockItem.IN_STOCK_FILTER, pk=item.pk).exists()


def kind_of(part_id):
    return Kind.SPOOL if part_id in spool_part_ids([part_id]) else Kind.REFILL


def location_name(location):
    return (location.pathstring or location.name)[:250] if location else ""


def item_snapshot(item):
    if item is None:
        return {}
    return {
        "stock_item": item.pk,
        "part": item.part_id,
        "quantity": num(item.quantity),
        "unit": item.part.units or "",
        "location": item.location_id,
    }


def reel_snapshot(reel):
    return {
        "status": reel.status,
        "stock_item": reel.stock_item_pk,
        "part": reel.part_pk,
        "part_name": reel.part_name,
        "kind": reel.kind,
        "unit": reel.unit,
        "registered_quantity": num(reel.registered_quantity),
        "location": reel.location_pk,
        "single_package": reel.single_package,
        "sealed": reel.sealed,
    }


def record_event(reel, action, user, *, source="dashboard", reason="", before=None, after=None):
    return ReelEvent.objects.create(
        reel=reel, action=action, user=user, user_name=user_name(user), source=source,
        reason=reason, before=before or {}, after=after or {},
    )


def reel_exceptions(reel, item, opened_ids, available):
    """Describe how an active reel's stock diverged from its registration.

    Native edits, splits, merges and deletions never imply consumption, so they are
    reported for review instead of being treated as usage.
    """
    if item is None:
        return [{"code": "missing", "label": "Stock item no longer exists", "recorded": num(reel.registered_quantity), "live": None}]
    problems = []
    if item.quantity <= 0:
        problems.append({"code": "depleted", "label": "Stock item is depleted", "recorded": num(reel.registered_quantity), "live": num(item.quantity)})
    elif not available:
        problems.append({"code": "unavailable", "label": "Stock item is not available", "recorded": None, "live": None})
    if item.part_id != reel.part_pk:
        problems.append({"code": "part_changed", "label": "Stock part changed", "recorded": reel.part_name, "live": item.part.full_name})
    elif (item.part.units or "") != reel.unit:
        problems.append({"code": "unit_changed", "label": "Stock unit changed", "recorded": reel.unit or "unspecified", "live": item.part.units or "unspecified"})
    if holds_several(item.part.units, item.quantity) and not (reel.single_package and not counted(item.part.units)):
        label = (f"Covers {num(item.quantity)} packages; split it so each has its own ID" if counted(item.part.units)
                 else f"Holds {num(item.quantity)} kg in one entry; split it, or confirm it is one reel")
        problems.append({"code": "multiple", "label": label, "recorded": None, "live": num(item.quantity)})
    if item.quantity > 0 and item.quantity != reel.registered_quantity:
        problems.append({"code": "quantity_changed", "label": "Stock quantity changed", "recorded": num(reel.registered_quantity), "live": num(item.quantity)})
    if reel.sealed:
        if item.location_id in opened_ids:
            problems.append({"code": "sealed_opened", "label": "Marked sealed but stored in the opened location", "recorded": reel.location_name, "live": location_name(item.location)})
    elif item.location_id not in opened_ids:
        problems.append({"code": "moved", "label": "Moved outside the opened location", "recorded": reel.location_name, "live": location_name(item.location) or "No location"})
    return problems


def _check_filament_item(scope, item):
    if item is None:
        raise NotFound("That stock item no longer exists.")
    if not scope.part_in_scope(item.part):
        raise ValidationError({"stock_item": "That stock item is not filament in the configured category."})
    if item.serialized:
        raise ValidationError({"stock_item": "Serialized stock is not supported for filament reels."})
    if not in_stock(item):
        raise ValidationError({"stock_item": "That stock item is not available in stock."})


def _check_expected(item, expected_quantity, expected_location=None, check_location=False):
    if expected_quantity is None:
        raise ValidationError({"expected_quantity": "Include the stock quantity you confirmed."})
    if parse_decimal(expected_quantity, "expected_quantity") != item.quantity:
        raise ReelConflict(f"The stock quantity changed to {num(item.quantity)}. Refresh and try again.")
    if check_location and expected_location != item.location_id:
        raise ReelConflict("The stock was moved since it was loaded. Refresh and try again.")


def _check_no_active_reel(item, exclude=None):
    reels = FilamentReel.objects.filter(stock_item=item, status=FilamentReel.Status.ACTIVE)
    if exclude is not None:
        reels = reels.exclude(pk=exclude.pk)
    existing = reels.first()
    if existing is not None:
        raise ReelConflict(f"That stock item already has reel ID {existing.code}.")


def _opened_destination(scope, location):
    destination = StockLocation.objects.filter(pk=location).first()
    if destination is None or not scope.is_opened(destination.pk):
        raise ValidationError({"location": "Choose a location inside the opened filament location."})
    if destination.structural:
        raise ValidationError({"location": "Structural locations cannot hold stock. Choose another location."})
    return destination


def _sealed_destination(scope, location):
    destination = StockLocation.objects.filter(pk=location).first()
    if destination is None or scope.is_opened(destination.pk):
        raise ValidationError({"location": "Sealed reels are stored outside the opened filament location. Choose another location."})
    if destination.structural:
        raise ValidationError({"location": "Structural locations cannot hold stock. Choose another location."})
    return destination


def counted(units):
    """Stock counted in packages: explicit each-units or no unit (InvenTree's default of pieces)."""
    return unit_key(units) in ("count", "unspecified")


def holds_several(units, quantity):
    """Whether one stock entry likely holds more than one physical package (above 1 kg for kg stock)."""
    key = unit_key(units)
    return quantity > 1 and (key == "kg" or key in ("count", "unspecified"))


def _single(item, amount):
    """An explicit package amount above 1 kg states that the package is one large reel."""
    return not counted(item.part.units) and amount > 1


def _package_amount(item, quantity):
    """Stock quantity that makes up one physical package, or None when kg/g stock gave none."""
    if counted(item.part.units):
        if quantity not in (None, "") and parse_decimal(quantity, "quantity") != 1:
            raise ValidationError({"quantity": "Each-tracked stock holds one package per unit."})
        return Decimal(1)
    if quantity in (None, ""):
        return None
    amount = parse_decimal(quantity, "quantity")
    if amount <= 0:
        raise ValidationError({"quantity": "Enter a quantity greater than zero."})
    return amount


def _add_reading(reel, user, value, field="remaining", source="dashboard"):
    value = parse_decimal(value, field)
    mode = reading_mode(reel)
    if mode == RemainingReading.Mode.KG:
        if reel.registered_quantity <= 0:
            raise ValidationError({field: "This reel has no recorded quantity to compare with."})
        if not 0 <= value <= reel.registered_quantity:
            raise ValidationError({field: f"Enter remaining kg from 0 to {num(reel.registered_quantity)}."})
        fraction = value / reel.registered_quantity
    else:
        if not 0 <= value <= 100:
            raise ValidationError({field: "Enter a remaining percentage from 0 to 100."})
        fraction = value / 100
    reading = RemainingReading.objects.create(
        reel=reel, recorded_by=user, recorded_by_name=user_name(user), mode=mode,
        entered_value=value, fraction=fraction.quantize(FRACTION_PLACES), source=source,
    )
    record_event(
        reel, ReelEvent.Action.REMAINING, user, source=source,
        after={"mode": mode, "value": num(value), "fraction": num(reading.fraction)},
    )
    return reading


def _record_full_reading(reel, user, source="dashboard"):
    """Record an explicit initial full reading when a sealed reel is opened."""
    mode = reading_mode(reel)
    if mode == RemainingReading.Mode.KG:
        if reel.registered_quantity <= 0:
            return None
        value = reel.registered_quantity
    else:
        value = Decimal(100)
    return _add_reading(reel, user, value, source=source)


def _create_reel(item, user, origin, code, source, single=False):
    fields = {
        "opened_at": None if origin == FilamentReel.Origin.SEALED else timezone.now(),
        "single_package": single,
        "stock_item": item,
        "stock_item_pk": item.pk,
        "part": item.part,
        "part_pk": item.part_id,
        "part_name": item.part.full_name[:250],
        "kind": kind_of(item.part_id),
        "unit": item.part.units or "",
        "registered_quantity": item.quantity,
        "location_pk": item.location_id,
        "location_name": location_name(item.location),
        "origin": origin,
        "source": source,
        "registered_by": user,
        "registered_by_name": user_name(user),
    }
    if code not in (None, ""):
        canonical = normalize_code(code)
        if canonical is None:
            raise ValidationError({"code": f"Use exactly {CODE_LENGTH} characters from {CODE_ALPHABET}."})
        candidates = [canonical]
    else:
        candidates = (generate_code() for _ in range(CODE_ATTEMPTS))

    for candidate in candidates:
        if FilamentReel.objects.filter(code=candidate).exists():
            if code:
                raise ValidationError({"code": f"Reel ID {candidate} is already in use. IDs are never reused."})
            continue
        try:
            with transaction.atomic():
                return FilamentReel.objects.create(code=candidate, **fields)
        except IntegrityError:
            if not FilamentReel.objects.filter(code=candidate).exists():
                raise ReelConflict("That stock item was identified by another request. Refresh and try again.")
            if code:
                raise ValidationError({"code": f"Reel ID {candidate} is already in use. IDs are never reused."})
    raise ReelConflict("Could not allocate an unused reel ID. Try again, or enter a custom ID.")


@transaction.atomic
def open_reel(scope, user, *, stock_item, location, expected_quantity, confirm_single, quantity=None,
              code=None, remaining=None, source="dashboard"):
    """Move one sealed package into the opened tree and give it a reel ID."""
    if confirm_single is not True:
        raise ValidationError({"confirm_single": "Confirm that you are opening one physical spool or refill."})
    item = lock_item(stock_item)
    _check_filament_item(scope, item)
    if item.location_id is None or scope.is_opened(item.location_id):
        raise ValidationError({"stock_item": "Only sealed stock with a location outside the opened location can be opened."})
    _check_no_active_reel(item)
    _check_expected(item, expected_quantity)
    destination = _opened_destination(scope, location)

    amount = _package_amount(item, quantity)
    if amount is None:
        raise ValidationError({"quantity": "Enter the stock quantity that belongs to this one package."})
    if amount > item.quantity:
        raise ValidationError({"quantity": f"Only {num(item.quantity)} is in stock."})
    if amount > item.unallocated_quantity():
        raise ValidationError({"quantity": "Part of this stock is allocated. Only unallocated stock can be opened."})

    before = item_snapshot(item)
    notes = "Opened filament reel"
    with plugin_operation():
        if amount < item.quantity:
            opened = item.splitStock(amount, destination, user, notes=notes)
            if opened is None:
                raise ReelConflict("InvenTree could not split this stock item.")
        else:
            if not item.move(destination, notes, user):
                raise ReelConflict("InvenTree could not move this stock item.")
            opened = item
    opened = lock_item(opened.pk)
    if opened is None or opened.location_id != destination.pk or opened.quantity != amount:
        raise ReelConflict("The opened stock did not match the request. Nothing was changed.")

    reel = _create_reel(opened, user, FilamentReel.Origin.OPENED, code, source, single=_single(item, amount))
    record_event(reel, ReelEvent.Action.OPENED, user, source=source,
                 before=before, after=reel_snapshot(reel))
    if remaining not in (None, ""):
        _add_reading(reel, user, remaining, source=source)
    else:
        _record_full_reading(reel, user, source=source)
    return reel


@transaction.atomic
def register_reels(scope, user, *, stock_item, expected_quantity, confirm_single, packages, quantity=None,
                   location=None, source="dashboard", sealed=False):
    """Give already-opened packages reel IDs without consuming stock.

    Each package is split off the stock entry (InvenTree splitStock) so every reel has its own
    stock item and can be moved and retired independently. When the packages take the whole
    entry, the last one keeps the original stock item. ``packages`` is a list of
    ``{"code": optional, "remaining": optional}``; ``quantity`` is the per-package amount for
    kg/g stock (omitted means one package that is the whole entry). With ``sealed`` the packages are
    unopened stock outside the opened location: they keep their location and are labelled as sealed.
    """
    if confirm_single is not True:
        raise ValidationError({"confirm_single": "Confirm that each reel ID is for one physical spool or refill."})
    if not isinstance(packages, list) or not packages or not all(isinstance(p, dict) for p in packages):
        raise ValidationError({"packages": "List at least one package."})
    item = lock_item(stock_item)
    _check_filament_item(scope, item)
    if sealed:
        if item.location_id is None or scope.is_opened(item.location_id):
            raise ValidationError({"stock_item": "Only sealed stock with a location outside the opened location can be labelled as sealed."})
    elif not scope.is_opened(item.location_id):
        raise ValidationError({"stock_item": "Only stock inside the opened filament location can be registered."})
    _check_no_active_reel(item)
    _check_expected(item, expected_quantity)
    if location in (None, ""):
        destination = item.location
    else:
        destination = _sealed_destination(scope, location) if sealed else _opened_destination(scope, location)

    amount = _package_amount(item, quantity)
    single = amount is not None and _single(item, amount)
    if amount is None:
        if len(packages) != 1:
            raise ValidationError({"quantity": "Enter the stock quantity that belongs to each package."})
        amount = item.quantity
    total = amount * len(packages)
    if total > item.quantity:
        raise ValidationError({"quantity": f"Only {num(item.quantity)} is in stock, not enough for {len(packages)} packages of {num(amount)}."})
    if total < item.quantity and total > item.unallocated_quantity():
        raise ValidationError({"quantity": "Part of this stock is allocated. Only unallocated stock can be split off."})
    codes = [normalize_code(p["code"]) if p.get("code") not in (None, "") else None for p in packages]
    if len({c for c in codes if c}) != len([c for c in codes if c]):
        raise ValidationError({"code": "Use a different reel ID for each package."})

    before = item_snapshot(item)
    takes_all = total == item.quantity
    created = []
    for index, package in enumerate(packages):
        whole = takes_all and index == len(packages) - 1
        with plugin_operation():
            if whole:
                if destination.pk != item.location_id and not item.move(destination, "Filament reel ID assigned", user):
                    raise ReelConflict("InvenTree could not move this stock item.")
                target = item
            else:
                target = item.splitStock(amount, destination, user, notes="Split one package off for a filament reel ID")
                if target is None:
                    raise ReelConflict("InvenTree could not split this stock item.")
        target = lock_item(target.pk)
        if target is None or target.location_id != destination.pk or target.quantity != amount:
            raise ReelConflict("The split stock did not match the request. Nothing was changed.")
        origin = FilamentReel.Origin.SEALED if sealed else FilamentReel.Origin.REGISTERED
        reel = _create_reel(target, user, origin, package.get("code"), source, single=single)
        after = reel_snapshot(reel)
        if not whole:
            after["split_from"] = item.pk
        record_event(reel, ReelEvent.Action.REGISTERED, user, source=source, before=before, after=after)
        if package.get("remaining") not in (None, "") and not sealed:
            _add_reading(reel, user, package["remaining"], field=f"packages.{index}.remaining", source=source)
        created.append(reel)
    return created


def _locked_sealed(code):
    reel = lock_reel(code)
    if reel.status != FilamentReel.Status.ACTIVE:
        raise ReelConflict(f"Reel {reel.code} is {reel.get_status_display().lower()}.")
    item = lock_item(reel.stock_item_id)
    if item is None or not in_stock(item):
        raise ReelConflict(f"{reel.code}'s stock is not available. Relink or retire it first.")
    return reel, item


def opened_now(reel, user=None, *, actor="", source="dashboard", reason="", before_location=None):
    """Record that a sealed reel was opened. The caller moves (or already moved) its stock."""
    if not reel.sealed:
        return False
    reel.opened_at = timezone.now()
    update_fields = ["opened_at"]
    if reel.rfid_deferred_at is not None:
        reel.rfid_deferred_at = None
        update_fields.append("rfid_deferred_at")
    reel.save(update_fields=update_fields)
    before = {"sealed": True}
    if before_location is not None:
        before.update(before_location)
    ReelEvent.objects.create(
        reel_id=reel.pk, action=ReelEvent.Action.OPENED, user=user, user_name=user_name(user) or actor[:150],
        source=source, reason=reason, before=before, after={"sealed": False, "location": reel.location_pk, "location_name": reel.location_name},
    )
    return True


@transaction.atomic
def open_sealed_reel(scope, user, *, code, location, remaining=None, source="dashboard"):
    """Open a reel that was labelled while sealed: move its stock into the opened location."""
    from .locations import note_location

    reel, item = _locked_sealed(code)
    if not reel.sealed:
        raise ReelConflict(f"{reel.code} is already opened.")
    _check_filament_item(scope, item)
    destination = _opened_destination(scope, location)
    before = {"location": item.location_id, "location_name": location_name(item.location)}
    if item.location_id != destination.pk:
        with plugin_operation():
            if not item.move(destination, f"Filament reel {reel.code}: opened", user):
                raise ReelConflict("InvenTree could not move this stock item.")
    note_location(scope.layout, reel, destination)
    reel.unknown_alert_dismissed_at = None
    reel.save()
    opened_now(reel, user, source=source, reason="Opened", before_location=before)
    if remaining not in (None, ""):
        _add_reading(reel, user, remaining, source=source)
    elif not reel.readings.exists():
        _record_full_reading(reel, user, source=source)
    return reel


def opened_from(reel):
    """Where an opened reel's stock was before it was opened, when that is known and still usable."""
    event = reel.events.filter(action=ReelEvent.Action.OPENED).order_by("-created_at", "-pk").first()
    if event is None:
        return None
    pk = (event.before or {}).get("location")
    return StockLocation.objects.filter(pk=pk, structural=False).first() if pk else None


def mark_sealed_warning(reel, readings=None):
    """Describe non-blocking warnings before returning an opened reel to sealed state."""
    if readings is None:
        readings = list(reel.readings.order_by("pk"))
    reasons = []
    if any(r.fraction < Decimal("1") for r in readings):
        reasons.append("This reel has a remaining reading below 100%.")
    if (
        any(r.source == "printer" for r in readings)
        or reel.events.filter(source="printers").exists()
        or reel.printer_events.exists()
    ):
        reasons.append("This reel has printer slot or telemetry history.")
    return {"warn": bool(reasons), "reasons": reasons}


@transaction.atomic
def mark_sealed(scope, user, *, code, location=None, reason="", source="dashboard"):
    """Correction: a reel recorded as opened is still sealed. Its stock goes back outside the opened location."""
    from .models import Slot

    reel, item = _locked_sealed(code)
    if reel.sealed:
        raise ReelConflict(f"{reel.code} is already sealed.")
    if Slot.objects.filter(reel_id=reel.pk).exists():
        raise ReelConflict(f"{reel.code} is in a printer slot. Unload it first.")
    if location in (None, ""):
        destination = opened_from(reel)
        if destination is None or scope.is_opened(destination.pk):
            raise ValidationError({"location": "Choose where the sealed package is stored."})
    else:
        destination = _sealed_destination(scope, location)
    before = reel_snapshot(reel) | {"location_name": reel.location_name}
    if item.location_id != destination.pk:
        with plugin_operation():
            if not item.move(destination, f"Filament reel {reel.code}: still sealed", user):
                raise ReelConflict("InvenTree could not move this stock item.")
    reel.opened_at = None
    reel.location_pk = destination.pk
    reel.location_name = location_name(destination)
    reel.unloaded_at = None
    reel.unloaded_notified_at = None
    reel.unknown_alert_dismissed_at = None
    reel.home_location = None
    reel.home_location_name = ""
    reel.save()
    record_event(reel, ReelEvent.Action.SEALED, user, source=source, reason=(reason or "").strip() if isinstance(reason, str) else "",
                 before=before, after=reel_snapshot(reel) | {"location_name": reel.location_name})
    return reel


def register_reel(scope, user, *, stock_item, expected_quantity, confirm_single, code=None, quantity=None,
                  remaining=None, location=None, source="dashboard"):
    """Identify one already-opened package, splitting it off the stock entry when it holds more."""
    return register_reels(
        scope, user, stock_item=stock_item, expected_quantity=expected_quantity, confirm_single=confirm_single,
        packages=[{"code": code, "remaining": remaining}], quantity=quantity, location=location, source=source,
    )[0]


@transaction.atomic
def batch_register_sealed(scope, user, *, batches, source="dashboard"):
    """Create sealed reel IDs across one or more unopened stock entries atomically.

    Each entry in ``batches`` is ``{"stock_item": pk, "expected_quantity": qty, "count": n,
    "quantity": optional_per_reel, "location": optional_loc_pk}``. Allows creating fewer
    IDs than the total unlabelled quantity so sealed stock can be tagged in waves.
    """
    if not isinstance(batches, list) or not batches:
        raise ValidationError({"batches": "Select at least one sealed stock entry."})
    total_requested = 0
    active_batches = []
    for idx, entry in enumerate(batches):
        if not isinstance(entry, dict):
            raise ValidationError({"batches": f"Entry {idx + 1} must be an object."})
        raw_count = entry.get("count", 0)
        try:
            count = int(raw_count)
        except (TypeError, ValueError):
            raise ValidationError({"batches": f"Entry {idx + 1} count must be a whole number."})
        if count < 0:
            raise ValidationError({"batches": f"Entry {idx + 1} count cannot be negative."})
        if count == 0:
            continue
        total_requested += count
        if total_requested > 100:
            raise ValidationError({"batches": "Generate at most 100 sealed reel IDs per batch."})
        active_batches.append((entry, count))
    if not active_batches:
        raise ValidationError({"batches": "Enter a count of at least 1 for at least one stock entry."})

    created = []
    for entry, count in active_batches:
        stock_pk = entry.get("stock_item")
        if stock_pk in (None, ""):
            raise ValidationError({"batches": "Each batch entry must include stock_item."})
        loc_pk = entry.get("location")
        reels_made = register_reels(
            scope, user,
            stock_item=int(stock_pk),
            expected_quantity=entry.get("expected_quantity"),
            confirm_single=True,
            packages=[{} for _ in range(count)],
            quantity=entry.get("quantity"),
            location=int(loc_pk) if loc_pk not in (None, "") else None,
            source=source,
            sealed=True,
        )
        created.extend(reels_made)
    return created


SPLITTABLE_PROBLEMS = {"multiple", "quantity_changed"}


@transaction.atomic
def split_reel(scope, user, *, code, expected_quantity, remaining=None, quantity=None, source="dashboard"):
    """Keep one package on a reel whose stock covers several; the rest becomes opened stock without an ID.

    Nothing is consumed: the extra packages are split off with InvenTree's splitStock into the same
    location, and the reel's registered quantity is corrected and audited.
    """
    reel = lock_reel(code)
    if reel.status != FilamentReel.Status.ACTIVE:
        raise ReelConflict("Only active reels can be split.")
    item = lock_item(reel.stock_item_id)
    # A recount is fine: splitting works from the live quantity, which the reel then records
    problems = [p for p in reel_exceptions(reel, item, scope.opened_ids, in_stock(item)) if p["code"] not in SPLITTABLE_PROBLEMS]
    if problems:
        raise ReelConflict("Resolve this reel's stock exceptions first: " + "; ".join(p["label"] for p in problems) + ".")
    _check_filament_item(scope, item)
    _check_expected(item, expected_quantity)
    keep = _package_amount(item, quantity)
    if keep is None:
        raise ValidationError({"quantity": "Enter the stock quantity that stays on this reel."})
    rest = item.quantity - keep
    if rest <= 0:
        raise ValidationError({"quantity": f"The reel only holds {num(item.quantity)}. Keep less than that."})
    if rest > item.unallocated_quantity():
        raise ValidationError({"quantity": "Part of this stock is allocated. Only unallocated stock can be split off."})
    if remaining in (None, ""):
        raise ValidationError({"remaining": "Confirm how much is left on this reel."})

    before = reel_snapshot(reel)
    with plugin_operation():
        split = item.splitStock(rest, item.location, user, notes=f"Split off filament reel {reel.code}: extra packages without a reel ID")
    if split is None:
        raise ReelConflict("InvenTree could not split this stock item.")
    item = lock_item(item.pk)
    if item is None or item.quantity != keep:
        raise ReelConflict("The split stock did not match the request. Nothing was changed.")
    reel.registered_quantity = keep
    reel.single_package = _single(item, keep)
    reel.save()
    record_event(reel, ReelEvent.Action.SPLIT, user, source=source,
                 reason=f"Split {num(rest)} off into stock #{split.pk}",
                 before=before, after=reel_snapshot(reel) | {"split_to": split.pk, "split_quantity": num(rest)})
    _add_reading(reel, user, remaining, source=source)
    return reel, split


@transaction.atomic
def confirm_single_package(scope, user, *, code, expected_quantity, source="dashboard"):
    """Record that a kg reel above 1 kg really is one package, clearing its review flag."""
    reel = lock_reel(code)
    if reel.status != FilamentReel.Status.ACTIVE:
        raise ReelConflict("Only active reels can be confirmed.")
    item = lock_item(reel.stock_item_id)
    _check_filament_item(scope, item)
    _check_expected(item, expected_quantity)
    if counted(item.part.units):
        raise ValidationError({"code": "Stock counted in packages holds one package per unit. Split it instead."})
    if not holds_several(item.part.units, item.quantity):
        raise ValidationError({"code": "This reel is not flagged as several packages."})
    before = reel_snapshot(reel)
    reel.single_package = True
    reel.registered_quantity = item.quantity
    reel.save()
    record_event(reel, ReelEvent.Action.CONFIRMED, user, source=source,
                 reason=f"{num(item.quantity)} kg is one reel", before=before, after=reel_snapshot(reel))
    return reel


QTY_ACCEPT_BLOCKERS = {"part_changed", "unit_changed"}


@transaction.atomic
def accept_quantity(scope, user, *, code, expected_quantity, reason="", source="dashboard"):
    """Accept a live stock recount on an active reel without changing InvenTree stock."""
    reel = lock_reel(code)
    if reel.status != FilamentReel.Status.ACTIVE:
        raise ReelConflict("Only active reels can accept a quantity change.")
    item = lock_item(reel.stock_item_id)
    _check_filament_item(scope, item)
    _check_expected(item, expected_quantity)
    if item.quantity == reel.registered_quantity:
        raise ReelConflict("The stock quantity already matches the recorded quantity.")
    problems = reel_exceptions(reel, item, scope.opened_ids, in_stock(item))
    blocking = [p for p in problems if p["code"] in QTY_ACCEPT_BLOCKERS]
    if blocking:
        raise ReelConflict("Resolve this reel's stock exceptions first: " + "; ".join(p["label"] for p in blocking) + ".")
    if holds_several(item.part.units, item.quantity):
        if counted(item.part.units):
            raise ValidationError({"code": "Stock counted in packages holds one package per unit. Split it instead."})
        if not reel.single_package:
            raise ValidationError({"code": "This stock holds more than 1 kg. Split it, or confirm it is one reel instead."})

    before = reel_snapshot(reel)
    note = (reason or "").strip() if isinstance(reason, str) else ""
    if not note:
        note = f"Accepted recounted quantity ({num(reel.registered_quantity)} \u2192 {num(item.quantity)})"
    reel.registered_quantity = item.quantity
    if item.quantity <= 1:
        reel.single_package = False
    reel.save()
    record_event(reel, ReelEvent.Action.QTY_ACCEPTED, user, source=source, reason=note,
                 before=before, after=reel_snapshot(reel))
    return reel


# A reel can still be retired when its stock was deleted, used up or recounted outside the
# dashboard, so it never stays active without stock.
RETIRABLE_PROBLEMS = {"missing", "depleted", "quantity_changed"}


def _retire_without_stock(reel, item, user, reason, note, source):
    """Close a reel whose stock already left InvenTree; nothing is removed, the last recorded quantity is logged."""
    label = ReelRetirement.Reason(reason).label
    retirement = ReelRetirement.objects.create(
        reel=reel, retired_by=user, retired_by_name=user_name(user), source=source, reason=reason, note=note,
        quantity=reel.registered_quantity, unit=reel.unit, kind=reel.kind,
        part=item.part if item else reel.part, part_pk=item.part_id if item else reel.part_pk,
        part_name=(item.part.full_name if item else reel.part_name)[:250], stock_item=item,
        stock_item_pk=reel.stock_item_pk, location_pk=reel.location_pk, location_name=reel.location_name,
        stock_deleted=item is None,
    )
    from .models import Slot
    from .printers import clear_placement

    for slot in Slot.objects.select_for_update().filter(reel=reel):
        clear_placement(slot)
        slot.save()
    before = reel_snapshot(reel)
    reel.status = FilamentReel.Status.RETIRED
    reel.save()
    record_event(reel, ReelEvent.Action.RETIRED, user, source=source, reason=note or label, before=before,
                 after=reel_snapshot(reel) | {"retirement": retirement.pk, "reason": reason, "stock_already_gone": True})
    return retirement


@transaction.atomic
def retire_reel(scope, user, *, code, reason, expected_quantity, expected_location, note="", source="dashboard"):
    """Remove an opened reel's whole recorded stock through InvenTree and record why."""
    if reason not in ReelRetirement.Reason.values:
        raise ValidationError({"reason": "Choose Fully consumed, Damaged/unusable or Other."})
    note = (note or "").strip() if isinstance(note, str) else ""
    if reason == ReelRetirement.Reason.OTHER and not note:
        raise ValidationError({"note": "Add a note when the reason is Other."})

    reel = lock_reel(code)
    if reel.status != FilamentReel.Status.ACTIVE:
        raise ReelConflict(f"Reel {reel.code} is already {reel.get_status_display().lower()}.")
    item = lock_item(reel.stock_item_id)
    problems = reel_exceptions(reel, item, scope.opened_ids, in_stock(item))
    blocking = [p for p in problems if p["code"] not in RETIRABLE_PROBLEMS]
    if blocking:
        raise ReelConflict("Resolve this reel's stock exceptions first: " + "; ".join(p["label"] for p in blocking) + ".")
    if item is None or item.quantity <= 0:
        return _retire_without_stock(reel, item, user, reason, note, source)
    _check_filament_item(scope, item)
    _check_expected(item, expected_quantity, expected_location, check_location=True)
    if item.is_allocated():
        raise ValidationError({"code": "This stock is allocated to an order. Remove the allocation first."})

    quantity = item.quantity
    item_pk, location_pk = item.pk, item.location_id
    label = ReelRetirement.Reason(reason).label
    with plugin_operation():
        if not item.take_stock(quantity, user, notes=f"Filament reel {reel.code} retired: {label}"):
            raise ReelConflict("InvenTree did not remove the stock. Nothing was recorded.")
    live = StockItem.objects.filter(pk=item_pk).first()
    if live is not None and live.quantity != 0:
        raise ReelConflict("InvenTree did not remove the full quantity. Nothing was recorded.")

    retirement = ReelRetirement.objects.create(
        reel=reel, retired_by=user, retired_by_name=user_name(user), source=source, reason=reason, note=note,
        quantity=quantity, unit=reel.unit, kind=reel.kind, part=item.part, part_pk=item.part_id,
        part_name=item.part.full_name[:250], stock_item=live, stock_item_pk=item_pk,
        location_pk=location_pk, location_name=location_name(item.location), stock_deleted=live is None,
    )
    from .models import Slot
    from .printers import clear_placement

    for slot in Slot.objects.select_for_update().filter(reel=reel):
        clear_placement(slot)
        slot.save()
    before = reel_snapshot(reel)
    reel.status = FilamentReel.Status.RETIRED
    if live is None:
        reel.stock_item = None
    reel.save()
    record_event(reel, ReelEvent.Action.RETIRED, user, source=source, reason=note or label,
                 before=before, after=reel_snapshot(reel) | {"retirement": retirement.pk, "reason": reason})
    return retirement


@transaction.atomic
def relink_reel(scope, user, *, code, stock_item, reason):
    """Staff correction: point a reel at the stock entry for the same physical package."""
    reason = require_text(reason, "reason")
    reel = lock_reel(code)
    if reel.status != FilamentReel.Status.ACTIVE:
        raise ReelConflict("Only active reels can be relinked.")
    item = lock_item(stock_item)
    _check_filament_item(scope, item)
    if item.pk == reel.stock_item_id:
        raise ValidationError({"stock_item": "The reel is already linked to that stock item."})
    if reel.sealed and (item.location_id is None or scope.is_opened(item.location_id)):
        raise ValidationError({"stock_item": "This reel is sealed. Choose stock outside the opened filament location."})
    if not reel.sealed and not scope.is_opened(item.location_id):
        raise ValidationError({"stock_item": "Choose stock inside the opened filament location."})
    _check_no_active_reel(item, exclude=reel)

    before = reel_snapshot(reel)
    reel.stock_item = item
    reel.stock_item_pk = item.pk
    reel.part = item.part
    reel.part_pk = item.part_id
    reel.part_name = item.part.full_name[:250]
    reel.kind = kind_of(item.part_id)
    reel.unit = item.part.units or ""
    reel.registered_quantity = item.quantity
    reel.location_pk = item.location_id
    reel.location_name = location_name(item.location)
    reel.save()
    record_event(reel, ReelEvent.Action.RELINKED, user, reason=reason, before=before, after=reel_snapshot(reel))
    return reel


def split_origin_info(reel, scope):
    """If this reel was split off an unlabelled stock entry that can still safely absorb it, describe that entry."""
    event = reel.events.filter(action__in=(ReelEvent.Action.OPENED, ReelEvent.Action.REGISTERED)).order_by("created_at", "pk").first()
    if event is None:
        return None
    origin_pk = (event.before or {}).get("stock_item")
    if not origin_pk or origin_pk == reel.stock_item_id:
        return None
    target = StockItem.objects.select_related("part", "location").filter(pk=origin_pk).first()
    if target is None or target.serialized or not in_stock(target):
        return None
    if target.part_id != reel.part_pk or (target.part.units or "") != reel.unit:
        return None
    if target.location_id is None or scope.is_opened(target.location_id):
        return None
    if target.location_id in scope.layout.printer_ids:
        return None
    if FilamentReel.objects.filter(stock_item_id=target.pk, status=FilamentReel.Status.ACTIVE).exists():
        return None
    return {
        "pk": target.pk,
        "quantity": num(target.quantity),
        "location_pk": target.location_id,
        "location_name": location_name(target.location),
    }


def _void_destination(scope, location):
    destination = StockLocation.objects.filter(pk=location).first()
    if destination is None or destination.structural:
        raise ValidationError({"location": "Choose a valid non-structural location for the stock."})
    if destination.pk in scope.layout.printer_ids:
        raise ValidationError({"location": "Cannot leave unlabelled stock in a printer slot location. Choose a storage or opened shelf."})
    return destination


@transaction.atomic
def void_reel(scope, user, *, code, reason, location=None, merge_into=None, source="dashboard"):
    """Staff correction: cancel a registration that should never have existed. The ID stays reserved."""
    from .models import Slot

    reason = require_text(reason, "reason")
    reel = lock_reel(code)
    if reel.status != FilamentReel.Status.ACTIVE:
        raise ReelConflict("Only active reels can be voided.")
    if Slot.objects.filter(reel_id=reel.pk).exists():
        raise ReelConflict(f"{reel.code} is in a printer slot. Unload it first.")

    before = reel_snapshot(reel)
    item = lock_item(reel.stock_item_id)
    after_extra = {}
    if item is not None and item.quantity > 0:
        if location in (None, ""):
            raise ValidationError({"location": "Choose where the linked stock should go when voiding this reel ID."})
        destination = _void_destination(scope, location)
        if merge_into not in (None, ""):
            if item.is_allocated():
                raise ValidationError({"merge_into": "This stock is allocated and cannot be merged. Remove the allocation or void without merging."})
            target = lock_item(int(merge_into))
            if target is None or target.pk == item.pk or target.serialized or not in_stock(target):
                raise ValidationError({"merge_into": "The target stock item is no longer available to merge into."})
            if target.part_id != item.part_id or (target.part.units or "") != (item.part.units or ""):
                raise ValidationError({"merge_into": "Cannot merge into stock with a different part or unit."})
            if FilamentReel.objects.filter(stock_item_id=target.pk, status=FilamentReel.Status.ACTIVE).exists():
                raise ValidationError({"merge_into": "Cannot merge into a stock item that carries an active reel ID."})
            if target.location_id != destination.pk or scope.is_opened(target.location_id):
                raise ValidationError({"merge_into": "Merge target must be sealed stock in the selected destination location."})
            expected_total = target.quantity + item.quantity
            notes = f"Voided filament reel {reel.code}: merged back into stock #{target.pk}"
            with plugin_operation():
                if item.location_id != destination.pk:
                    if not item.move(destination, notes, user):
                        raise ReelConflict("InvenTree could not move this stock item.")
                    item = lock_item(item.pk)
                target.merge_stock_items([item], user=user, location=destination, notes=notes)
            merged = lock_item(target.pk)
            if merged is None or merged.quantity != expected_total:
                raise ReelConflict("The merged stock total did not match. Nothing was changed.")
            after_extra["merged_into"] = target.pk
            after_extra["destination"] = destination.pk
            after_extra["destination_name"] = location_name(destination)
            reel.stock_item = None
            reel.location_pk = destination.pk
            reel.location_name = location_name(destination)
        else:
            if item.location_id != destination.pk:
                with plugin_operation():
                    if not item.move(destination, f"Filament reel {reel.code} voided: {reason}"[:250], user):
                        raise ReelConflict("InvenTree could not move this stock item.")
            after_extra["destination"] = destination.pk
            after_extra["destination_name"] = location_name(destination)
            reel.location_pk = destination.pk
            reel.location_name = location_name(destination)

    reel.status = FilamentReel.Status.VOIDED
    reel.save()
    record_event(reel, ReelEvent.Action.VOIDED, user, source=source, reason=reason,
                 before=before, after=reel_snapshot(reel) | after_extra)
    return reel


@transaction.atomic
def reverse_retirement(scope, user, *, retirement, reason, location=None, source="dashboard"):
    """Staff correction: restore the exact removed stock and reactivate the same reel ID."""
    from part.models import Part

    reason = require_text(reason, "reason")
    record = ReelRetirement.objects.select_for_update().filter(pk=retirement).first()
    if record is None:
        raise NotFound("That retirement record does not exist.")
    if RetirementReversal.objects.filter(retirement=record).exists():
        raise ReelConflict("That retirement was already reversed.")
    reel = FilamentReel.objects.select_for_update().get(pk=record.reel_id)
    latest = reel.retirements.order_by("-retired_at", "-pk").first()
    if reel.status != FilamentReel.Status.RETIRED or latest is None or latest.pk != record.pk:
        raise ReelConflict("Only the latest retirement of a retired reel can be reversed.")

    notes = f"Reversed retirement of filament reel {reel.code}: {reason}"
    printer_ids = scope.layout.printer_ids
    item = lock_item(record.stock_item_id)
    if item is not None:
        if item.part_id != record.part_pk or (item.part.units or "") != record.unit:
            raise ReelConflict("The original stock item changed part or unit. Restore it manually instead.")
        if item.quantity != 0:
            raise ReelConflict("The original stock item already has stock. It may have been restored separately.")
        if item.serialized:
            raise ReelConflict("The original stock item is serialized. Restore it manually instead.")
        _check_no_active_reel(item)
        if location not in (None, ""):
            destination = StockLocation.objects.filter(pk=location).first()
            if destination is None or destination.structural:
                raise ValidationError({"location": "Choose a valid non-structural location."})
            if destination.pk in printer_ids:
                raise ValidationError({"location": "Cannot un-retire a reel into a printer slot location. Choose a shelf or storage location."})
            if item.location_id != destination.pk:
                with plugin_operation():
                    if not item.move(destination, notes, user):
                        raise ReelConflict("InvenTree did not move the stock to the chosen location.")
        elif item.location_id is None:
            raise ReelConflict("The original stock item has no location. Choose a shelf or storage location.")
        with plugin_operation():
            if not item.add_stock(record.quantity, user, notes=notes):
                raise ReelConflict("InvenTree did not restore the stock.")
        replacement = False
    else:
        part = Part.objects.filter(pk=record.part_pk).first()
        if part is None or not scope.part_in_scope(part):
            raise ReelConflict("The original part no longer exists in the filament category.")
        if (part.units or "") != record.unit:
            raise ReelConflict("The part's unit changed since retirement. Restore it manually instead.")
        dest_pk = location if location not in (None, "") else record.location_pk
        destination = StockLocation.objects.filter(pk=dest_pk).first()
        if destination is None or destination.structural:
            raise ValidationError({"location": "Choose a valid non-structural location."})
        if destination.pk in printer_ids:
            raise ValidationError({"location": "Cannot un-retire a reel into a printer slot location. Choose a shelf or storage location."})
        item = StockItem(part=part, location=destination, quantity=record.quantity)
        item.save(user=user, notes=notes)
        replacement = True

    item = lock_item(item.pk)
    if item is None or item.quantity != record.quantity or not in_stock(item):
        raise ReelConflict("The restored stock is not available. Nothing was changed.")

    RetirementReversal.objects.create(
        retirement=record, reversed_by=user, reversed_by_name=user_name(user), reason=reason,
        stock_item_pk=item.pk, replacement=replacement,
    )
    before = reel_snapshot(reel)
    reel.status = FilamentReel.Status.ACTIVE
    reel.stock_item = item
    reel.stock_item_pk = item.pk
    reel.location_pk = item.location_id
    reel.location_name = location_name(item.location)
    # Keep opened/sealed state consistent with the restored location (outside opened tree = sealed).
    if item.location_id is not None and item.location_id not in printer_ids:
        if scope.is_opened(item.location_id):
            if reel.opened_at is None:
                reel.opened_at = timezone.now()
        else:
            reel.opened_at = None
            reel.unknown_alert_dismissed_at = None
    reel.save()
    record_event(reel, ReelEvent.Action.REVERSED, user, source=source, reason=reason, before=before,
                 after=reel_snapshot(reel) | {"retirement": record.pk, "replacement": replacement})
    from .locations import to_unloaded

    # Stock restored into a printer slot location the reel is no longer in waits to be shelved.
    if item.location_id in printer_ids:
        to_unloaded(scope.layout, reel, user=user, reason="Retirement reversed; not in a printer slot")
    reel.refresh_from_db()
    return reel


def reading_mode(reel):
    return RemainingReading.Mode.KG if unit_key(reel.unit) == "kg" else RemainingReading.Mode.PERCENT


@transaction.atomic
def record_remaining(scope, user, *, code, value, source="dashboard"):
    """Store an estimate of what is left. It never changes InvenTree stock."""
    reel = lock_reel(code)
    if reel.status != FilamentReel.Status.ACTIVE:
        raise ReelConflict("Remaining estimates can only be recorded for active reels.")
    return _add_reading(reel, user, value, field="value", source=source)


def unknown_remaining_alert_state(reel, readings):
    """Classify a reel's clearable 'Unknown Remaining' alert."""
    if reel.status != FilamentReel.Status.ACTIVE or reel.sealed or readings:
        return "none"
    return "dismissed" if reel.unknown_alert_dismissed_at is not None else "open"


@transaction.atomic
def dismiss_unknown_alert(scope, user, *, code, source="dashboard"):
    """Clear an active opened reel's Unknown Remaining alert without fabricating a reading."""
    reel = lock_reel(code)
    if reel.status != FilamentReel.Status.ACTIVE:
        raise ReelConflict("Only active reels have unknown remaining alerts.")
    if reel.sealed:
        raise ReelConflict("Sealed reels do not have an unknown remaining alert.")
    if reel.readings.exists():
        raise ReelConflict("This reel already has a remaining reading.")
    if reel.unknown_alert_dismissed_at is not None:
        raise ReelConflict("This reel's unknown remaining alert is already cleared.")
    reel.unknown_alert_dismissed_at = timezone.now()
    reel.save(update_fields=["unknown_alert_dismissed_at"])
    record_event(reel, ReelEvent.Action.DISMISSED, user, source=source, reason="Unknown remaining alert cleared")
    return reel


def alert_state(readings, dismissals, low_percent):
    """Classify a reel's low-remaining alert.

    ``readings`` and ``dismissals`` must be in creation order. After a dismissal, only a
    reading strictly lower than both the reading before it and the dismissed level reopens
    the alert, and only while the latest reading is still at or below the threshold.
    """
    if not readings:
        return "unknown"
    threshold = Decimal(low_percent) / 100
    if readings[-1].fraction > threshold:
        return "ok"
    if not dismissals:
        return "open"
    dismissal = dismissals[-1]
    previous = dismissal.fraction
    for reading in readings:
        if reading.pk <= dismissal.reading_id:
            continue
        if reading.fraction < previous and reading.fraction < dismissal.fraction:
            return "open"
        previous = reading.fraction
    return "dismissed"


@transaction.atomic
def dismiss_alert(scope, user, *, code):
    reel = lock_reel(code)
    if reel.status != FilamentReel.Status.ACTIVE:
        raise ReelConflict("Only active reels have low alerts.")
    readings = list(reel.readings.order_by("pk"))
    dismissals = list(reel.dismissals.order_by("pk"))
    if alert_state(readings, dismissals, scope.low_percent) != "open":
        raise ReelConflict("This reel has no open low alert.")
    latest = readings[-1]
    dismissal = LowAlertDismissal.objects.create(
        reel=reel, reading=latest, fraction=latest.fraction, dismissed_by=user, dismissed_by_name=user_name(user),
    )
    record_event(reel, ReelEvent.Action.DISMISSED, user, after={"reading": latest.pk, "fraction": num(latest.fraction)})
    return dismissal
