"""Keep reel IDs attached to their stock when stock is split or merged in InvenTree itself.

InvenTree has no signals for splits and merges, and a merge deletes the absorbed stock items,
which would leave their reels without stock. These wrappers around StockItem.can_merge,
merge_stock_items and splitStock make native operations reel-aware:

- Stock items that each carry an active reel ID can never be merged (each reel needs its own
  stock entry). InvenTree's merge form shows the reason; merge-on-transfer moves the stock instead.
- When one merged item carries a reel, the reel follows the surviving item.
- When a reel's stock is split, the reel stays on the original item.
- When a reel's whole stock is moved, the reel records its new location (and home shelf), and a
  manual printer-slot assignment it was moved away from is cleared.

In both cases the reel's recorded quantity and location follow the stock and the change is
written to the reel history. Nothing counts as usage.
"""

import contextlib
import contextvars
import functools
import logging

from django.core.exceptions import ValidationError
from django.db import transaction

logger = logging.getLogger("inventree")

_MARKER = "_tileview_reel_hook"
_FLAG = "_tileview_plugin_operation"


def _operation_flag():
    """One flag per process, kept on StockItem so reloaded copies of this module share it."""
    from stock.models import StockItem

    flag = getattr(StockItem, _FLAG, None)
    if flag is None:
        flag = contextvars.ContextVar("tileview_plugin_operation", default=False)
        setattr(StockItem, _FLAG, flag)
    return flag


@contextlib.contextmanager
def plugin_operation():
    """Dashboard services that split stock themselves record their own reel events."""
    flag = _operation_flag()
    token = flag.set(True)
    try:
        yield
    finally:
        flag.reset(token)


def _ready():
    from .scope import app_ready

    return app_ready()


def _models():
    """The registered model classes.

    InvenTree can reload plugin modules, so module-level model imports may be stale; the app
    registry always has the classes the foreign keys point at.
    """
    from django.apps import apps

    return apps.get_model("tile_view_plugin", "FilamentReel"), apps.get_model("tile_view_plugin", "ReelEvent")


def _active_reels(item_pks):
    FilamentReel, _ = _models()

    pks = [pk for pk in item_pks if pk]
    if not pks:
        return FilamentReel.objects.none()
    return FilamentReel.objects.filter(stock_item_id__in=pks, status=FilamentReel.Status.ACTIVE)


def merge_conflict(item, other):
    """Codes of the active reels that make two stock items unmergeable, or None."""
    if other is None or not item.pk or not other.pk or item.pk == other.pk:
        return None
    codes = sorted(_active_reels([item.pk, other.pk]).values_list("code", flat=True))
    return codes if len(codes) > 1 else None


def follow_stock(reel, item, user, action, reason, extra=None):
    """Point a reel at the stock that now holds it and record how InvenTree changed it."""
    from .reels import location_name, num, reel_snapshot, user_name

    _, ReelEvent = _models()

    if item is None:
        return
    changed = (
        reel.stock_item_id != item.pk or reel.registered_quantity != item.quantity
        or reel.location_pk != item.location_id
    )
    if not changed:
        return
    before = reel_snapshot(reel)
    if item.quantity > reel.registered_quantity:
        reel.single_package = False
    reel.stock_item = item
    reel.stock_item_pk = item.pk
    reel.registered_quantity = item.quantity
    reel.location_pk = item.location_id
    reel.location_name = location_name(item.location)
    reel.save()
    after = reel_snapshot(reel) | {"quantity": num(item.quantity)} | (extra or {})
    # reel_id rather than reel: after a plugin reload the instance may come from an older model class
    ReelEvent.objects.create(
        reel_id=reel.pk, action=action, user=user, user_name=user_name(user), source="inventree",
        reason=reason, before=before, after=after,
    )


def _wrap_can_merge(original):
    @functools.wraps(original)
    def can_merge(self, other=None, raise_error=False, **kwargs):
        result = original(self, other=other, raise_error=raise_error, **kwargs)
        if not result or not _ready():
            return result
        codes = merge_conflict(self, other)
        if codes:
            message = (
                f"These stock items carry filament reel IDs {', '.join(codes)}. Each reel ID needs its own "
                "stock entry, so they cannot be merged. Retire a reel in the Filament Dashboard first."
            )
            if raise_error:
                raise ValidationError(message)
            return False
        return result

    return can_merge


def _wrap_merge(original):
    @functools.wraps(original)
    def merge_stock_items(self, other_items, *args, **kwargs):
        if _operation_flag().get() or not _ready():
            return original(self, other_items, *args, **kwargs)
        from stock.models import StockItem

        FilamentReel, ReelEvent = _models()
        others = [other_items] if isinstance(other_items, StockItem) else list(other_items or [])
        with transaction.atomic():
            tracked = list(_active_reels([self.pk, *(other.pk for other in others)]).values_list("pk", "stock_item_id"))
            result = original(self, other_items, *args, **kwargs)
            if not tracked:
                return result
            survivor = StockItem.objects.select_related("location").filter(pk=self.pk).first()
            # InvenTree cancels a refused merge without raising, so only follow absorbed items that are gone
            remaining = set(StockItem.objects.filter(pk__in=[source for _, source in tracked]).values_list("pk", flat=True))
            user = kwargs.get("user")
            for reel in FilamentReel.objects.select_for_update().filter(pk__in=[pk for pk, _ in tracked]):
                source = dict(tracked)[reel.pk]
                if source != self.pk and source in remaining:
                    continue
                if source == self.pk:
                    reason = "Other stock merged into this reel's stock in InvenTree"
                else:
                    reason = f"Stock #{source} merged into stock #{self.pk} in InvenTree; the reel ID moved with it"
                follow_stock(reel, survivor, user, ReelEvent.Action.STOCK_MERGED, reason, {"merged_from": source})
            return result

    return merge_stock_items


def _wrap_split(original):
    @functools.wraps(original)
    def splitStock(self, quantity, location=None, user=None, **kwargs):
        if _operation_flag().get() or not _ready():
            return original(self, quantity, location, user, **kwargs)
        from stock.models import StockItem

        from .reels import num

        FilamentReel, ReelEvent = _models()

        with transaction.atomic():
            new_item = original(self, quantity, location, user, **kwargs)
            if new_item is None:
                return new_item
            reel = FilamentReel.objects.select_for_update().filter(
                stock_item_id=self.pk, status=FilamentReel.Status.ACTIVE,
            ).first()
            if reel is None:
                return new_item
            item = StockItem.objects.select_related("location").filter(pk=self.pk).first()
            follow_stock(
                reel, item, user, ReelEvent.Action.STOCK_SPLIT,
                f"{num(new_item.quantity)} split off into stock #{new_item.pk} in InvenTree; the reel ID stayed on stock #{self.pk}",
                {"split_to": new_item.pk, "split_quantity": num(new_item.quantity)},
            )
            return new_item

    return splitStock


def _wrap_move(original):
    @functools.wraps(original)
    def move(self, location, notes, user, **kwargs):
        if _operation_flag().get() or not _ready():
            return original(self, location, notes, user, **kwargs)
        with transaction.atomic():
            moved = original(self, location, notes, user, **kwargs)
            if moved and location is not None and self.location_id == location.pk:
                from .locations import after_native_move

                after_native_move(self, location, user)
            return moved

    return move


def _block_native_edits_enabled():
    """Whether native stocktake/add_stock/take_stock edits on active reels are blocked."""
    from .locations import active_plugin
    from .scope import BLOCK_NATIVE_REEL_STOCK_EDITS

    plugin = active_plugin()
    if plugin is None:
        return True
    try:
        return bool(plugin.get_setting(BLOCK_NATIVE_REEL_STOCK_EDITS))
    except Exception:
        return True


def _wrap_delete(original):
    @functools.wraps(original)
    def delete(self, *args, **kwargs):
        if not _operation_flag().get() and _ready() and self.pk:
            reel = _active_reels([self.pk]).first()
            if reel is not None:
                raise ValidationError(
                    f"This stock item carries active filament reel ID {reel.code}. "
                    "Retire, void, or relink it in the Filament Dashboard before deleting this stock item."
                )
        return original(self, *args, **kwargs)

    return delete


def _wrap_save(original):
    @functools.wraps(original)
    def save(self, *args, **kwargs):
        if not _operation_flag().get() and _ready() and self.pk and not self._state.adding:
            reel = _active_reels([self.pk]).first()
            if reel is not None and self.part_id and self.part_id != reel.part_pk:
                raise ValidationError(
                    f"This stock item carries active filament reel ID {reel.code} and cannot be reassigned "
                    "to a different part. Void or relink the reel in the Filament Dashboard first."
                )
        return original(self, *args, **kwargs)

    return save


def _wrap_qty_edit(original):
    @functools.wraps(original)
    def wrapper(self, *args, **kwargs):
        if not _operation_flag().get() and _ready() and self.pk and _block_native_edits_enabled():
            reel = _active_reels([self.pk]).first()
            if reel is not None:
                raise ValidationError(
                    f"This stock item carries active filament reel ID {reel.code}. "
                    "Count, adjust, or retire it in the Filament Dashboard or Pi Reader "
                    "(or turn off 'Block native stock edits on active reels' in Filament Settings)."
                )
        return original(self, *args, **kwargs)

    return wrapper


def install():
    """Wrap the StockItem methods with this module's hooks. Safe to call repeatedly."""
    from stock.models import StockItem

    hooks = (
        ("can_merge", _wrap_can_merge),
        ("merge_stock_items", _wrap_merge),
        ("splitStock", _wrap_split),
        ("move", _wrap_move),
        ("delete", _wrap_delete),
        ("save", _wrap_save),
        ("stocktake", _wrap_qty_edit),
        ("add_stock", _wrap_qty_edit),
        ("take_stock", _wrap_qty_edit),
    )
    for name, wrap in hooks:
        current = getattr(StockItem, name, None)
        if current is None:
            logger.warning("tileview: StockItem.%s not found; reel IDs are not protected for this operation", name)
            continue
        # Re-wrap the original on every install so a reloaded plugin never runs stale hook code
        while getattr(current, _MARKER, False):
            current = current.__wrapped__
        wrapped = wrap(current)
        setattr(wrapped, _MARKER, True)
        setattr(StockItem, name, wrapped)
