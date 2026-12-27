# inventree-part-tiles

An [InvenTree](https://inventree.org) plugin that adds a large-tile gallery view panel to part categories, plus a **Filament Dashboard** panel for tracking filament stock, reel IDs, burn rate and reorders.

![Tile View Screenshot](https://raw.githubusercontent.com/integralmedia/inventree-part-tiles/main/docs/screenshot.png)

## Requirements

- InvenTree ≥ 0.16.0
- Python ≥ 3.10

---

## Installation (Docker)

This method clones the repo into the InvenTree data directory, which is already bind-mounted inside the container at `/home/inventree/data`. No changes to `docker-compose.yaml` are required.

### Step 1 — Clone the repo into inventree-data

Replace `/path/to/inventree/data/inventree-data` with the host path of your `inventree-data` volume (the directory that contains `plugins.txt`, `media/`, `static/`, etc.).

```bash
git clone https://github.com/integralmedia/inventree-part-tiles.git \
    /path/to/inventree/data/inventree-data/inventree-part-tiles
```

### Step 2 — Add the plugin to `plugins.txt`

Open `inventree-data/plugins.txt` and add the container-side path as the last line:

```
/home/inventree/data/inventree-part-tiles
```

The file should look similar to this:

```
# InvenTree Plugins (uses PIP framework to install)

inventree-dymo-plugin==1.1.1
/home/inventree/data/inventree-part-tiles
```

### Step 3 — Restart the InvenTree server

InvenTree reads `plugins.txt` on startup and runs `pip install` for each entry. Restarting the server container is sufficient — a full stack restart is not required.

```bash
docker restart inventree-server
```

### Step 4 — Enable the plugin

1. Go to **InvenTree → Settings → Plugin Settings**
2. Find **"Part Tile View"** (key: `tileview`)
3. Click **Enable**

### Step 5 — Collect static files

InvenTree copies static files only for **active** plugins, so this must run after enabling:

```bash
docker exec inventree-server invoke static
```

The **Tile View** panel will now appear on all Part Category pages.

### Step 6 — Enable the Filament Dashboard (optional)

The Filament Dashboard stores reel IDs and history in its own database tables, so it needs InvenTree's app integration:

1. Go to **Settings → Plugin Settings** and turn on **Enable app integration** (and **Enable URL integration** if it is not already on).
2. Restart the server, then apply the plugin migrations:

```bash
docker restart inventree-server
docker exec inventree-server invoke migrate
docker restart inventree-worker
```

3. Open the **Part Tile View** plugin settings and check **Filament category**, **Opened filament location**, **Reorder cover (days)** and **Low reel alert (%)**.

Until app integration is on and the migrations are applied, the panel shows a short message explaining what to enable instead of data.

---

## Updating

To pull in new changes from GitHub:

```bash
git -C /path/to/inventree/data/inventree-data/inventree-part-tiles pull

docker exec inventree-server pip install --upgrade /home/inventree/data/inventree-part-tiles
docker restart inventree-server
docker exec inventree-server invoke migrate
docker exec inventree-server invoke static
docker restart inventree-worker
```

---

## Uninstalling

### Step 1 — Disable the plugin

Go to **InvenTree → Settings → Plugin Settings**, find **"Part Tile View"**, and click **Disable**.

### Step 2 — Remove from `plugins.txt`

Delete the line `/home/inventree/data/inventree-part-tiles` from `inventree-data/plugins.txt`.

### Step 3 — Uninstall the pip package

```bash
docker exec inventree-server pip uninstall -y inventree-part-tiles
```

### Step 4 — Restart the server

```bash
docker restart inventree-server
```

### Step 5 — Remove collected static files

```bash
docker exec inventree-server rm -rf /home/inventree/data/static/plugins/tileview
```

### Step 6 — Delete the cloned repository

```bash
rm -rf /path/to/inventree/data/inventree-data/inventree-part-tiles
```

---

## Features & Usage

Navigate to any **Part Category** in InvenTree. The **Tile View** panel appears alongside the standard panels. Filters, category selections, and display options are saved to your InvenTree account and restored across browsers and sessions. Previous browser-only display settings are not imported. Tile size remains browser-local. Turn on the plugin's **Enable URL Integration** option to use account preferences and opened-filament totals.

### Tile Grid

Parts are displayed as image cards in a responsive grid. Each card shows the part image (or a placeholder if none is set), and whichever fields are enabled in the **Display** panel. Clicking a card or its image navigates to the part detail page.

### Opened Filament

Tiles with opened stock under **3D Printing Filaments** (category ID `120`) show one badge with the total on-hand amount in kg. Hover over the tile or activate the badge to see separate spool and refill amounts. The **With Spool** checkbox identifies spools; unchecked or missing values count as refills. Template totals include all their filament variants, even those hidden by the current view.

In the Tile View toolbar, open **Settings** to choose the opened stock location from the stock location tree. The saved location is selected and expanded when the dialog opens; type in the filter box to show matching locations and their parents. The default is **Opened & In-Use Filamenets** (ID `875`). Stock in the selected location or any of its descendants is included. Staff can save the selection for the entire instance. The **Enable URL Integration** plugin option in InvenTree must be enabled for totals to load.

### Search

Type in the search box to filter parts by name, IPN, or description. Results update automatically after a short debounce delay — no need to press Enter.

### Sort

Use the sort dropdown to order parts by:

| Option | Description |
|---|---|
| Name A→Z / Z→A | Alphabetical by full part name |
| IPN A→Z / Z→A | Alphabetical by Internal Part Number |
| Stock ↓ / ↑ | Highest or lowest stock quantity first |
| Newest / Oldest | By creation date |

### Filters

Click **Filters** to open the filter panel. Each filter has three states:

- **Any** (default) — no filter applied
- **Yes** — only show parts where this is true
- **No** — only show parts where this is false

Available filters: **Active**, **Assembly**, **Component**, **Purchaseable**, **Salable**, **Trackable**, **Virtual**, **Has Stock**, **Templates only**.

Set **Opened filament only** to **Yes** to show filaments with on-hand stock in the configured opened-filament location or its sublocations. Templates count opened stock from their filament variants. Set it to **Any** to turn the filter off.

On the Filament Dashboard, set **Needs review only** to **Yes** to show only filaments with a reel to review or opened stock that still needs splitting (see [Reel IDs](#reel-ids)).

Multiple filters can be active simultaneously. Filters combine with any active search.

### Categories and Clear all

Use **Categories** to select categories explicitly. With no selections, Tile View uses the current page's category. **Filters**, **Categories**, and **Display** each show a red badge when they have non-default selections, and their dropdowns highlight those choices.

**Clear all** appears when any of those badges is visible. It clears filters, category selections, and search text, and restores the default display options. It doesn't reset sort, tile size, or the opened-filament location. Search text alone doesn't show **Clear all** and isn't saved to your account.

### Display Options

Click **Display** to choose which fields appear on each tile:

| Field | Description |
|---|---|
| Name | Full part name (always recommended) |
| IPN | Internal Part Number |
| Description | Part description text |
| Stock | Current stock quantity. Shows total rollup stock for template parts |
| Category | The part category name |
| Revision | Part revision identifier |
| Active badge | Shows an Active or Inactive badge on each tile |

Changes take effect immediately. Fields that differ from their defaults, enabled grouping options, and selected parameter templates count toward the **Display** badge.

### Tile Size

The **Size** slider in the toolbar adjusts tile width from 120 px to 340 px. The grid reflows automatically. Your preferred size is saved and restored on your next visit.

### Hover Popover

Hovering over a tile for ~320 ms shows a popover with additional detail:

- Full part name, IPN, and description
- Category
- Stock quantity (with units if set)
- Default stock location
- Live breakdown of stock quantities by location (fetched on demand and cached)

Move the mouse onto the popover itself to keep it visible while you read it.

### Group Variants

Enable **Group variants** in the **Display** panel to collapse template parts and their variants into a single tile. The template card shows a stacked-layers overlay icon, and its variants are listed below the image with their individual stock quantities. Variants that belong to a template not present in the current category are shown as standalone tiles.

This mode performs a single bulk fetch of all parts in the category rather than paginated fetches, and sorts them client-side according to the selected sort order.

### Custom Parameter Columns

The **Display** panel dynamically loads all parameter templates defined in your InvenTree instance. Each appears as a toggleable pill under the **Parameters** section. Enabling a parameter fetches its values for all loaded parts and displays them on each tile. Multiple parameters can be shown simultaneously.

Parameter values are fetched once and cached for the session — switching a parameter off and back on does not re-fetch.

### Infinite Scroll

In normal (non-grouped) mode, parts load 48 at a time. As you scroll toward the bottom, the next page is fetched automatically. A status bar above the grid shows how many parts are currently visible out of the total matching the current search and filters.

### Filament Dashboard

The **Filament Dashboard** panel appears on the configured filament category and its subcategories. It shows one card per filament (variant templates are grouped, like **Group Variants**). Each card has the part image on the left and all information to the right. It uses the same search, **Filters** and **Categories** menus as the Tile View. Sort by reorder urgency, most used, highest burn rate or name. The period menu offers the last 30, 90, 180 or 365 days, or a custom range. Your choices are saved to your account. Press **?** in the toolbar for a short guide.

The chips above the list count filaments, filaments to reorder, reels almost empty and items to review (reels needing review plus opened stock entries that still need splitting). Click the last two to see them with a button to deal with each one; the review list also has **Show only filaments that need review**, which turns on the **Needs review only** filter.

Each card shows:

- Under the image: **Code**, **Colour**, **Brand** and **HEX** (with a colour swatch), read from the `Filament Code`, `Filament Colour`, `Filament Brand` and `Filament HEX Code` parameters on the template or its variants. Also **Last ordered** (date and a link to the purchase order) and **Last price** for the latest spool and refill. Only placed, on-hold and completed purchase orders count. The price is the line's purchase price per supplier pack, in the order's currency.
- A title of **Brand - Type - Colour** (the type is the part's category, such as `PLA Matte`), linking to the part, with the InvenTree part name in small text below.
- **On hand**, **Used** (in the selected period), **Burn rate**, **Cover** (days until stock runs out at that rate) and **On order**.
- One bar per unit (kg, g, count): used (gray), opened (blue), sealed (green), no location (yellow), needs review (orange) and on order (striped violet). The legend lists only the parts that are present.
- A **Variant** table listing spool and refill variants, even ones with no stock. It shows sealed inventory, the number of in-use loads and how much is left, on-order and used amounts, and the last price. Sealed stock measured by weight shows the quantity and number of stock entries, not a guessed package count. In-use quantities without an estimate use the nominal stock quantity and are marked accordingly. Select the variant name to manage its stock.
- Up to two hints that say what to do next, such as reorder, assign IDs or review a reel.

A filament is flagged **Reorder** when its cover is below **Reorder cover (days)** or any variant is below its InvenTree minimum stock. Turn on **Count on-order** to include open purchase orders when calculating cover. **Preliminary** means fewer than 30 days of reel history in the selected period.

Stock is classified by location: anything under **Opened filament location** is opened, anything in another location is sealed, and stock without a location has no location. The **With Spool** checkbox parameter marks spools; anything else counts as a refill.

The Filament Dashboard has two tabs: **Filament** (the reorder overview) and **Reels**, which shows all current filament stock, sealed or opened, with or without a reel ID. The dashboard remembers which tab you used last. Reels are grouped by filament type (the part category), then by status: **Needs review**, **Opened without ID**, **Opened**, **Sealed · labelled**, and **Sealed**. Type headers show per-status counts and can be collapsed. Filter by type, use the status chips (each shows its count), or search by reel ID, filament name or code, type, stock number, or location. Every reel action is available on the row: assign ID, open, remaining, retire, and so on. The toolbar links to Printers. The glowing **Reels** tab badge counts each numbered reel once if it needs shelving, has a stock exception or printer-slot location mismatch, is low on filament, or is suggested for retirement. The opened-stock notice on a filament card switches to the Reels tab with **Opened without ID** selected. A sealed stock entry can hold multiple packages: opening one gives just that package a reel ID and leaves the rest sealed. You can also label packages before opening them. Retired reels stay in Reel ID lookup and variant history rather than the Reels tab.

#### Reel IDs

Every opened spool or refill gets a 4-character reel ID such as `M2SX` or `8AG3`. The ID identifies one load of filament, not the physical spool. Once the load is depleted, retire its ID. When you mount a new refill on the empty spool, label it with the new load's ID. IDs use `A–Z` and `2–9`, leaving out `I`, `O`, `0` and `1`, and are never reused.

Hover over a reel ID pill or focus it with the keyboard to see the filament type, colour, brand, InvenTree location, and a bar showing the percentage remaining. Visible reel bars refresh about every five seconds from the latest saved estimate. The bar animates when a fresh printer observation confirms the reel is loaded (not necessarily printing). An assigned slot without a fresh observation is labelled separately. Fully consumed reels show 0% left; reels without an estimate say so. Clicking a reel ID in a stock list or printer slot still opens its details and history.

Select a variant and press **Open spool** or **Open refill** next to a sealed stock entry. The dialog asks for:

1. Which package to open (already selected when the variant has only one sealed package).
2. Where it goes (one of your opened locations; the last one is remembered).
3. The reel ID: generate one, or type the ID already printed on your label.
4. Optionally, how much is left (defaults to full).

The confirmation screen shows the ID in large type to write on the spool. Choose **Open another** to continue with the next package.

##### Sealed reels

Unopened packages can get reel IDs too, so you can label and find them before they are opened. Press **Assign ID** next to a sealed stock entry: each package is split off into its own stock entry and stays where it is. Sealed reels can be stored in any InvenTree location; only opened reels belong under the opened filament location.

A sealed reel's ID pill has a lock icon, a green dashed outline and a green background. Its popover and details show **Package: Sealed**; opened reels show the date they were opened. Sealed reels are listed under **Sealed** with an **Open spool** or **Open refill** button. Opening keeps the same ID and moves the stock to the opened location you choose. A sealed reel is also opened automatically when:

- it is loaded in a printer slot (tag read or assigned by hand), or
- its stock is moved into the opened filament location in InvenTree.

If a reel was recorded as opened but the package is still sealed, choose **Mark as still sealed…** (reel **⋯** menu or reel details). Its stock moves back out of the opened location; the dialog suggests the location it came from. Reels in a printer slot must be unloaded first. A sealed reel whose stock ends up in the opened location by other means is flagged under **Needs review**.

Reels created before version 2.8.0 count as opened.

The variant modal shows its stock in sections:

- **In use** — each reel's ID, location, opened date and remaining amount, with **Remaining**, **Retire** and a **⋯** menu (details and history, copy ID, dismiss alert, and staff-only **Relink** and **Void ID**).
- **Needs review** — reels whose stock item was changed outside the dashboard (moved, quantity or part changed, depleted, unavailable or deleted), or that cover several packages in one stock entry (**Split**, or **One reel** for kg stock).
- **Opened without an ID** — press **Assign ID** for stock that was opened before reel tracking. Entries holding several packages (more than 1 counted package, or more than 1 kg) show an orange badge and count as needing review until they are split.
- **Sealed** (with **Assign ID** to label sealed packages, and **Open spool** or **Open refill**) and **No location**. Sealed reels with an ID are listed here too. On-order amounts stay on the dashboard.
- **Retired loads** — hidden by default. Enable **Show retired** to browse them or enter an exact reel ID to find one without enabling the toggle. Staff can **Reverse** a retirement.

Each reel ID gets its own stock entry. When **Assign ID** is used on an opened stock entry holding more than one package (for example a quantity of 2 refills), the dialog warns that it will split the entry: each new reel gets one package in a new stock entry and the rest stay without an ID. Choose how many reel IDs to assign at once, where the new entries go (defaults to the current location) and how much is left on each reel. For stock counted in kg, enter the amount per package. Splitting only moves stock; nothing counts as usage. Parts with no units set are treated as counted packages.

**Split reel…** (reel **⋯** menu, reel details, or the **Split** button in Needs review) fixes a reel that already covers several packages: the reel keeps one package (or the kg amount you enter), the rest moves to a new stock entry in the same location without an ID, and you confirm how much is left on the reel (it starts at the reel's latest reading, such as a printer estimate). Split-off packages start at 100% when you assign their IDs. Reels counted in kg are flagged for review when they hold more than 1 kg. If the entry really is one large spool (for example a 3 kg reel), press **One reel** (or **Confirm one reel…** in the **⋯** menu or reel details) to clear the flag for good. Counted packages cannot be confirmed this way; split them instead.

**Remaining** records an estimate in kg or percent; reels at or below **Low reel alert (%)** count as almost empty. **Retire** marks a reel fully consumed (counts as usage), damaged/unusable or other, and removes its stock. Leave the stock quantity at its nominal package amount (for example 1 kg) until the reel is retired. Burn rate is calculated only from fully consumed retirements recorded by the dashboard.

Splitting and merging stock in InvenTree's own stock pages keeps reel IDs attached to stock:

- **Split** — the reel ID stays on the original stock entry and its recorded quantity follows the stock. The split-off entry has no ID; assign one from the dashboard.
- **Merge** (including **Merge** on a stock transfer) — when one of the merged entries carries a reel ID, the ID moves to the surviving entry. If that entry now holds several packages it is flagged for review; split it. Entries that each carry a reel ID are never merged: InvenTree's merge form shows which IDs block it, and a transfer moves the stock without merging. Retire a reel first if the stock really should be combined.
- These changes show in the reel history as **Stock split in InvenTree** or **Stock merged in InvenTree**. Nothing counts as usage.

A reel whose stock was deleted, used up or recounted in InvenTree stays listed under **Needs review** and can always be retired. When its stock is already gone, retiring records the reel's last known quantity and leaves stock untouched.

Type an ID in the **Reel ID** box in the toolbar to see any reel, including retired ones, with its history. Manual remaining estimates appear in history; automatic printer estimates are still saved and used for the current remaining amount and alerts, but do not appear in the history list.

Each reel shows its **Printer slot**, linked **Bambu RFID** tag and whether **Printer estimates** are on. See [Bambu Lab printers](#bambu-lab-printers).

Visible reel meters refresh their saved estimates every five seconds. The **Slots & tags** view refreshes reported slot estimates about every 20 seconds, even for slots without a linked reel. The fill uses the filament color when known. Amber glows indicate low filament or an issue to review; red indicates near-empty filament, missing or depleted stock, or a reel identity conflict. Low-filament glows get stronger as the reel empties. With reduced motion enabled, warnings use a static outline.

Hover over, keyboard-focus or tap a meter to see the current warnings, estimate and its source and time when known, reel or link status, and location. A failed refresh keeps the last known value and marks it as unavailable for live updates.

#### Bambu Lab printers

Optional. A small **collector** container keeps a local MQTT connection to each Bambu Lab printer (LAN, no Bambu cloud). Bambu has no public REST API; local MQTT on TCP 8883 is the only source of AMS data. The collector reports which spool is in each AMS or external slot, its RFID tag, material, colour and the printer's remaining estimate. The plugin decides what that means for reels. It is the single source of truth for printers, tag links, rules and history.

```
Bambu printers ──MQTT/TLS 8883──▶ collector container ──HTTPS (API token)──▶ InvenTree + Part Tiles
               ──SSDP UDP 2021──▶  (discovery, optional)                      (registry, tag links, UI, audit)
```

Press the **printer** button in the dashboard toolbar:

- **Slots & tags** (everyone): every printer, AMS unit and slot with colour, material, printer estimate and the reel in it. States: *Linked*, *Unlinked tag* (press **Link…** and enter the reel ID on the spool), *No tag* (press **Assign…** for spools without a Bambu RFID: search open reels by name, filament code, type or reel ID, or choose **Generate a new reel ID** and pick the sealed stock, or opened stock without an ID, that the spool came from; results are grouped by filament with spool and refill variants together and colour matches first), *Manual* (**Clear** removes a hand assignment), *Tag in two slots*, *Retired reel* (unlink the tag), *Empty*, *Not current* (no recent report) and *Not tracked*. **Unlinked tags** lists every tag seen that has no reel yet.
- **Settings** (staff): collector key approval, printers found on the network, adding/editing printers and access codes, certificate trust, AMS and slot names, **Position verified** and **Do not track this slot**, and recent printer activity.

How it behaves:

- A Bambu RFID tag is linked to a reel once. After that, inserting the spool in any AMS moves the reel's **Printer slot** automatically, and printer estimates are saved as remaining readings (source *printer*) when **Printer remaining estimates** is on. A reading is saved when the spool is inserted, its tag is linked, estimates are turned on, or the estimate changes. Printer estimates win over manual ones; a manual estimate stays until the printer reports a new value.
- Printers report the material, sub-brand (`PLA Basic`) and colour but not Bambu's product code (such as `10100`). The dashboard matches them against each filament's category and **Filament HEX Code** and shows the likely filament with its **Filament Code** on unlinked and untagged slots. **Link…** and **Assign…** list the matching filaments with their open reels that have no tag yet; click a reel ID to fill it in. If the spool in the printer is a new package, **Open new reel…** opens a sealed spool or refill of that filament, gives it a new reel ID and links the tag to it in one step (nothing is opened if the link fails). Matching keeps to the reported product line (category name equals the sub-brand, else starts with the material) and ranks by colour difference (CIE ΔE; *Close match* is under 6).
- A linked reel shows **Check reel** when the printer reports a clearly different colour (ΔE over 30) or product line than the reel's filament.
- A reused tag (for example, a refill on an old spool) must be unlinked first. Unlinking needs a reason and is audited.
- Turn printer estimates off per reel (reel details) or per filament (**Printer estimates** in the variant modal). Slots are still tracked.
- When the printer estimate reaches **Suggest retiring at (%)** the reel appears under **Reels to retire**. Reels are never retired automatically.
- The dashboard shows a banner when the collector is offline or not approved, a printer cannot connect, or a printer stops reporting.
- Unknown tags and conflicts notify the **Printer notification group** (default: all staff).

##### Stock locations for printer slots

With **Move reels with printer slots** on (default), InvenTree stock follows the reels:

```
Opened filament location (e.g. "Opened & In-Use Filaments")
├── Printers                      (structural)
│   └── X1C bay 1                 (structural)
│       ├── AMS A                 (structural, moves with the AMS serial)
│       │   ├── Slot 1 … Slot 4   (one stock location per slot)
│       └── External          (external spool holder)
├── Unloaded – needs shelving     (queue)
└── Rack A / Shelf 2 …            (your shelves)
```

- Printer, AMS and slot locations are created and renamed automatically and keyed to serial numbers, so an AMS moved to another printer takes its location with it. Staff can point a printer, AMS or slot at any existing location in the opened tree (**Printers › Settings**, slot **Edit…**) or reset it to automatic.
- When a printer reports a reel in a slot (RFID link or **Assign…**), its stock moves into the slot location. When the slot empties, or the reel is cleared or seen elsewhere, it moves to **Unloaded – needs shelving** and its reel ID glows red until shelved. A missing AMS, an offline printer or one blank tag read does not move anything.
- Use **Reels → Needs shelving** to see waiting reels and eligible loose opened stock. The overview shelving tile and the reel details' **Choose shelf…** action open this view. Shelve a reel to its **home shelf** with one click, use **Shelve…** on any row to pick a shelf in place, or select multiple entries (individually, per filament type, or with **Select all**) to shelve them together from the floating bottom dock. **+ New shelf** opens a modal to create a shelf location. A reel's home shelf is remembered whenever it leaves a shelf.
- A shelf is any non-structural location in the opened tree outside Printers and Unloaded. Location types (*Filament shelf*, *Printer slot*, …) are assigned so InvenTree shows icons.
- Moving stock by hand in InvenTree is respected: moving a hand-assigned reel out of its slot clears the assignment; moving an RFID-linked reel out shows **Stock elsewhere** on the slot with **Move stock here**. Slots also warn about other stock left in their location.
- **Printers › Settings › Stock locations** (staff): **Preview sync** lists what would change, **Sync now** creates missing locations, moves loaded reels into their slots and queues loose opened stock in the root location. Run it once after enabling the feature. It is safe to run again.
- Stock with several packages under one stock item is never moved into a slot.
- Moves apply to every accepted printer report, including delayed ones replayed by the collector after an outage.
- Barcode scanning of shelf and reel labels is planned; the shelving service is ready for it.

Settings: **Move reels with printer slots** (on), **Printers location** and **Unloaded location** (empty = created under the opened location), **Shelving reminder (hours)** (24; notifies the printer notification group about reels waiting longer, 0 = off).

##### Setup

1. **Service user.** Create an InvenTree user such as `bambu-collector` (no roles or groups needed). Create an API token for it (Admin › Users › API tokens, or log in as that user). Choose it in the plugin setting **Printer collector user**. Only that user can call the collector endpoints.
2. **Token secret.** On the Docker host, save the token. The container runs as uid 10001, so the file must be readable:
   ```bash
   mkdir -p secrets && printf '%s' 'inv-…token…' > secrets/bambu_collector_token && chmod 644 secrets/bambu_collector_token
   ```
3. **Start the collector.** The InvenTree compose file defines `bambu-collector` under the `bambu` profile:
   ```bash
   docker compose --profile bambu up -d --build bambu-collector
   docker compose logs -f bambu-collector
   ```
   It uses host networking so it can hear printer discovery broadcasts, and calls InvenTree on `http://127.0.0.1:${INVENTREE_HTTP_PORT}`. Its RSA key and delivery queue live in the `bambu-collector-data` volume.
4. **Approve the collector.** The log prints a fingerprint. Open **Printers › Settings**, compare the fingerprint and press **Approve**. Revoking the key wipes all stored access codes. A new container generates a new key that needs approval again.
5. **Add printers.** Discovered printers appear under **Found on the network**; press **Add…**. Or use **Add printer…** with the serial number and IP. Enter the **access code** shown on the printer's network settings. The code is encrypted with the collector's public key; InvenTree cannot read it back. LAN-only mode is not required. Give each printer a DHCP reservation.
6. **Trust the certificate.** The collector reads the printer's TLS certificate without sending credentials, then offers it. Compare the subject (the printer serial) and press **Trust certificate**. The collector then connects only to that exact certificate. A changed certificate (factory reset or board swap) stops the connection until you trust it again.
7. **Link tags.** Load Bambu spools; their tags appear as **Unlinked tags**. In **Link tag to reel**, pick or enter the reel ID on the spool. If it has no ID, choose **Assign ID** next to the matching opened stock (spool or refill variant), or **Open new reel** for a sealed package. Either action can generate the ID and link the tag together. Assign untagged spools by hand.
8. Turn on **Printer remaining estimates** once the slot data looks right.

Plugin settings: **Printer remaining estimates** (default off), **Printer collector user**, **Printer notification group**, **Printer data freshness (minutes)** (15), **Printer full refresh (minutes)** (15), **Unlinked tag reminder (hours)** (0 = once per insertion), **Suggest retiring at (%)** (0 = off), **Printer history retention (days)** (90; audit events are kept), **Printer discovery** (on).

##### Networking and VLANs

- The collector needs **TCP 8883** to every printer. Routing across VLANs is fine.
- Discovery needs the printers' **SSDP NOTIFY broadcasts on UDP 2021** to reach the Docker host. Broadcasts do not cross VLANs. Either relay UDP 2021 or add those printers by IP; discovery is only a convenience.
- Bambu printers accept a small number of local MQTT clients (Bambu Studio, Handy, Home Assistant and so on). The collector uses one connection per printer and backs off when a printer refuses because of the client limit.
- Check health with `docker inspect -f '{{.State.Health.Status}}' inventree-stable-bambu-collector`. With host networking, `http://127.0.0.1:${BAMBU_COLLECTOR_HEALTH_PORT}/` on the Docker host (default 18765; the image default is 8765) returns key status, queue depth and per-printer state.

##### Tested hardware

| | Status |
|---|---|
| X2D | SSDP discovery and TLS certificate fetch verified on real hardware |
| X1C, H2C, X2D MQTT reports | Parsed from Bambu Studio's published message format. Pilot on each printer before enabling estimates |
| AMS (original), AMS 2 Pro, AMS HT, external spool | Supported by the parser (tray presence, RFID UUID, remaining, humidity). Verify slot numbering with **Position verified** |
| Non-Bambu spools | No RFID. Assign by hand; printers report no remaining estimate |

Pilot each printer: add it, trust the certificate, then check that **Slots & tags** matches the physical AMS (slot numbers, colours, empty slots) before turning on **Printer remaining estimates**.

The collector code is in [`collector/`](collector/). Tests: `docker build -t part-tiles-bambu-collector:dev collector && docker run --rm -v $PWD/collector/tests:/app/tests:ro part-tiles-bambu-collector:dev python -m unittest discover -s tests`.

The future RFID check-in/out and label-printing services can use the same pattern: a separate container with its own service user, calling plugin endpoints, with Part Tiles as the source of truth.

---

## License

MIT
