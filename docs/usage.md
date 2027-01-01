# Usage

The interface is Swedish and works on phones and desktops. Every active account
shares the same catalogue and inventory. Wine details can be searched and
imported from Systembolaget or entered manually, and all cellar data is stored
locally.

## Working with the application

1. **Viner → Lägg till vin** creates a wine profile. Enter its name, type, producer, origin, grapes, bottle size, and optional vintage, or use **Sök på Systembolaget** beside **Namn** (see below). Saving a profile starts with zero bottles.
2. **Inställningar** creates or renames storage locations and sets your own default location, saved as soon as you choose it (with a Save fallback when JavaScript is unavailable). The default is selected when you open Cellar without an explicit location filter. Bottles without a location appear as **Utan plats**.
3. **Källare → Lägg till flaskor** adds bottles of an existing wine. Choose a location, quantity, actual vintage, and price paid per bottle. Opening the form from a wine preselects it and prefills its vintage and retail price as editable values. With browser scripting enabled, choosing a wine in the general form fills blank or untouched year and price fields without replacing manual edits. Leave an unknown price blank; zero is a valid price.
4. **Drick** consumes one bottle. When bottles differ by vintage, location, or price, select the group to consume from.
5. Open a wine in **Källare**, then use **Redigera flaska** to correct or move one bottle. **Historik** records additions, consumption, corrections, and moves. The wine detail page also has **Lägg till flaskor** beside **Tillgängliga flaskor**.
6. **Viner** lets you edit, archive, restore, or delete profiles. Only unused profiles can be deleted. Archived wines with available bottles remain in Cellar; restore a profile before adding more bottles.
7. **Sök bland sparade viner** searches local records in Cellar or Wines, together with the current filters. Wines also filters by type and sorts by title, wine creation date, or latest bottle addition. Opening details and returning keeps that context.
8. Upload a photo in the wine editor. JPEG, PNG, WebP and HEIC/HEIF are supported, up to 20 MB and 40 megapixels. Photos are private, orientation is corrected, and display copies omit phone metadata. Choose the file again after an error or expired session; the remaining form input is preserved.
9. Each account has one review per wine. **Lägg till recension** changes to **Redigera recension** after you save, and editing replaces your dated score and/or note. Scores use half-star steps from 1 to 5; blank is unrated. Reviews remain visible in details and **Historik**, which filters by wine and action.
10. **Ta bort flaska** records a gift, loss or inventory adjustment. **Hantera plats** archives a location, moves its available bottles to another location or Unassigned, or restores it. Historical references are retained.

The footer names the version the installation runs and links to the project on GitHub.

## Search and import

**Sök på Systembolaget** beside **Namn** opens the import screen with whatever you typed there; you can also refine the search directly on the import screen by name, producer, full article number, or copied product link, and filter by wine **Typ** (which updates automatically and is cached per query and type). Results show one row per wine with a cached preview thumbnail and every package size in a single choice beside **Välj**, labelled with size, retail price and article number. More results follow on the next page.

Choosing a size opens the normal wine form filled in from Systembolaget, and you may correct anything before saving. The profile is saved without bottles, the retail price is stored as provider data with its retrieval time, and the price you paid stays a per-bottle field. A product you already own opens its existing profile instead of creating a second one. The product image comes with the import: one bounded download, re-encoded like an upload, kept in the local media directory, and shown only while the profile has no photo of your own.

The import also fills the tasting profile Systembolaget publishes for the product: country and region, alcohol, sugar, taste group, packaging, colour, aroma, taste, serving suggestion, the taste scales for body, tannins and fruit acid, and whether the wine is organic or discontinued. Those are provider statements, so the import is not the last word: open the wine and correct any of them under **Från Systembolaget** on the edit screen, including leaving a taste scale blank when it was never recorded. The aroma needs one extra read of the product page and stays empty when that page is unavailable, so it is the field most likely to need typing by hand. The source vintage is stored on the profile and used as an editable suggestion for bottles you add later, never as a claim about what is already in your cellar.

Search and import need internet access. If Systembolaget cannot be reached, is limiting requests, or answers in a form Vinkoll cannot read, the reason is shown in Swedish and the form keeps everything you typed; save it without provider data or switch to manual entry. Every other screen stays local. A product image that is missing or unreadable is skipped without a message and never blocks the save.

## Markdown snapshots

In **Inställningar → Skapa Markdown**, each section has its own Generate, raw-text preview and Copy action. **Alla viner, betyg och anteckningar** includes the full catalogue, archived/empty profiles, general notes and all reviews. **Aktuella flaskor** includes only available bottles within its own location scope, with grouped quantities and an explicit empty result. Both snapshots include the local timestamp/timezone and work without external services. If clipboard access is unavailable, select and copy the preview manually. Ordinary forms work without JavaScript; locally served HTMX keeps the two previews visible together when enabled.

## Saved input and retries

Inventory changes and their history are saved together. Retrying a bottle addition or consumption does not repeat the change, and concurrent bottle edits are detected before saving. Forms preserve unsaved input after a session expires.

If a session expires while saving, sign in again to recover the form. Browser drafts stay in the current tab and exclude passwords. If another edit has changed a bottle, use **Kasta osparade uppgifter och ladda om** to discard your draft and load the current details.

## Preferred store

The preferred Systembolaget store can be searched by name or city in **Inställningar**, or entered manually as a name and ID; leading zeroes are preserved. Live store availability checks follow in a later stage.

## Sign-in

Username/password sign-in, password changes, and operator-managed accounts are supported. Every signed-in account can access all cellar records; grant accounts only to trusted household members.
