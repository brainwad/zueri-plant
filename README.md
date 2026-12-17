# Zürich public plans map

Slippy map of the public street-plan displays (öffentliche Planauflagen) of the
Tiefbauamt Stadt Zürich, current and archived:

*   [Planauflagen nach Stadtkreisen](https://www.stadt-zuerich.ch/de/planen-und-bauen/projekte-und-ausschreibungen/oeffentliche-ausschreibungen-auflage/ausschreibungen-im-strassenraum/oeffentliche-planauflagen/planauflagen-nach-stadtkreisen.html)
*   [Planauflagen-Archiv](https://www.stadt-zuerich.ch/de/planen-und-bauen/projekte-und-ausschreibungen/oeffentliche-ausschreibungen-auflage/ausschreibungen-im-strassenraum/oeffentliche-planauflagen/planauflagen-archiv.html)

The plan PDFs are converted into vector data per layer, georeferenced against
the cadastral survey and drawn with MapLibre GL on the city's cadastral survey
map (with the swisstopo light base map as an alternative).

Live at https://zueri-plant.pages.dev/.

![The whole city: one box per plan sheet](docs/overview.jpg)

![Zoomed in on project 15020, Sihlhölzlibrücke (plan 4916-72)](docs/plan.jpg)

## Run

Needs python3 with numpy, pycairo and PyGObject (`GdkPixbuf`), poppler
(`pdftocairo`, `pdftotext`, `pdfinfo`), and ImageMagick (`convert`).
Data goes to `~/zurich_plans_data` (outside the source tree).

```shell
python3 -B pipeline/fetch.py             # plan list, PDFs, perimeters of current plans
python3 -B pipeline/fetch_extra.py       # optional: older archived plans (back to 2020)
./pipeline/fetch_ref.sh                  # city cadastral survey reference data (WFS)
python3 -B pipeline/fetch_ref_border.py  # optional: neighbouring municipalities' survey
python3 -B pipeline/build.py             # per-PDF extraction + georeferencing, index
python3 serve.py --port 8417             # http://<host>:8417/
```

`build.py` caches per-document results in `~/zurich_plans_data/work/docs` (and
traffic-order maps in `work/vv`); re-runs skip cached documents of the current
pipeline version and reuse stored georeferencing when only vector extraction
changes (`--force` to redo all, `--regeoref` to redo georeferencing,
`--only ID,...` for single planauflagen or documents).

## How it works

*   **Data source**: the iframe app on the city pages reads
    `https://taz.stadt-zuerich.ch/baustellenliste-planauflage/data/*.json`
    (lists, per-planauflage documents); PDFs are under `files/planauflagen/{id}/`.
    Optionally, `fetch_extra.py` adds older planauflagen (back to 2020) from
    the IG Quartierparkplätze archive (`quartierparkplaetze.ch/archiv`) that
    are no longer on the official list; that site is never linked (an entry
    gets a link only if the Wayback Machine has the city's own page).
*   **Layers**: every PDF optional-content group (OCG) is mapped to one of the
    common categories of the TAZ plan standard (01 Titelblatt ... 09
    Anschlussprojekte) by name (`layers.py`). The page is rendered with
    `pdftocairo -svg` once per category with only that category's OCGs on
    (layer state rewritten through an incremental update); the SVG is parsed
    into polygons, polylines and text-glyph outlines, clipped and with dashes
    expanded (`svgparse.py`). PDFs without layers are split into the same
    categories heuristically after georeferencing (`split_flat_plan` in
    `build.py`): by colour, opacity, shape and size, and for the grey linework
    by its distance to the cadastral survey (base data vs. existing state);
    demolition hatching (double slashes) is picked out first (`split_abbruch`).
*   **Georeferencing** (`georef.py`): the plan's base-data linework is matched
    against land cover, parcels and single objects of the Amtliche Vermessung
    (the city's survey, plus the canton's survey of neighbouring municipalities
    along the city boundary when `fetch_ref_border.py` has been run):
    FFT cross-correlation over all rotations at the title-block scale, a fine
    search, then ICP to the exact edges. Search windows come from the WFS
    perimeters of current plans, public-transport stop names (via
    geo.admin.ch), addresses, street names (in titles, file names and sheet
    text), survey parcel/building numbers on the sheet, or already
    georeferenced sheets of the same planauflage / project. A sheet is
    accepted when the base linework lies on survey edges with a median residual
    of a few centimetres (wrong matches: about 25 cm, i.e. random) and enough
    of it (15-45 %, depending on the residual) lies within 25 cm of an edge.
    A final affine step absorbs slightly anisotropic exports.
*   **Projects and versions**: the project number (TAZ Bau-Nr.) is voted from
    all plan documents of a planauflage (incl. profiles): the title-block field
    next to 'Plan-Nr.' and plan numbers count most, then DGN names in the layer
    tree and file names; a number seen only in free text (often an adjacent
    project's label) is not enough. ERZ collection-point plans fall back to
    their `BASöG` number when no Bau-Nr. is found. Planauflagen of the same
    project are its versions. Without a number, a planauflage only joins one
    with (nearly) the same title and an overlapping footprint, otherwise it
    stands alone. Projects are categorised as road projects, traffic orders
    (noise abatement without construction plans) or waste collection points,
    and listed newest publication first.
*   **Sheet furniture**: full-height vertical lines that separate a title /
    legend column (with no survey linework beyond them), and content far from
    the matched survey linework, are moved to the title layer.
*   **Traffic-order maps** (`vvmap.py`): projects without a georeferenced plan
    (typically Strassenlärmsanierungen) use the 'Geplanter Vollzug' panel of
    their Verkehrsvorschriften PDF: a north-up web-map raster with the measures
    drawn on top as vectors. The raster's edges are matched against the survey
    (scale search with FFT correlation, then ICP); the vectors become the
    'Vordergrund (Verkehrsvorschriften)' layer and the raster image the
    'Hintergrund (Verkehrsvorschriften)' layer.
    Small raster symbols placed on the map (e.g. speed-limit signs) are traced
    into filled polygons, one stacked layer per colour, and added to the
    vectors.
*   **Drittprojekte**: content of the "Anschlussprojekt" layer is split into
    spatial clusters; the project number in each cluster's label is read. On
    layered PDFs, a fragment is hidden when its label names another project
    that has a georeferenced plan of its own.
*   **Web app** (`web/`): no build step. Plan vectors load per sheet for all
    sheets in view from zoom 15.5, drawn on an 80 % white backdrop.
    Overlapping sheets are stacked by kind of content across all sheets
    (backdrops, base-data fills, project fills, lines, text), so the opaque
    base data of one plan (filled streets and buildings) does not hide another
    plan. Plan files
    are fetched and decoded in MapLibre's worker (`plan://` protocol), not on
    the main thread; sheets out of view stay cached up to 30 sheets / 40 MB of
    plan files (uncompressed; `size` per sheet in `index.json`).
    Every project with rendered plan details gets a colour: an outline around
    its sheets and an entry in the 'Angezeigt / Showing' section of the list
    (radio buttons to pick the version if there are several).
    Sheets of other versions that cover substantially different ground (less
    than half of their bbox within the selected version's sheets, e.g. a long
    project published in sections) are shown alongside as footprints; at plan
    zoom as undrawn boxes in the project's colour.
    Each drawn sheet has a tab with its plan number (`planNr` in `index.json`:
    ELO business number for traffic orders, plan number from the title block
    for plans, else the file name) on its top border, linking to the sheet's
    PDF (where available), with an eye button to hide individual sheets.
    Measuring tool (ruler button): click points; from the third point on, each
    point lies on the line through the previous two unless Shift is held.
    Measurements stay (in `localStorage`) until selected and deleted (Del /
    Backspace or the delete button).
    Publication date filter: a month track with start/end knobs (calendar
    months, at least one; pushing a knob past the other moves both). Projects
    with a version published in the window are listed, and that version is
    shown by default. Only the current month selected means the last month up
    to today.

## License

The code and documentation in this repository are dedicated to the public
domain under [CC0 1.0](LICENSE). They were written by AI and are probably not
copyrightable anyway; CC0 just removes any doubt.

Not covered by CC0:

- The screenshots in `docs/` and the link preview image `web/og.jpg` show
  third-party content: the base map (© swisstopo) and the cadastral survey and
  plan drawings (© Stadt Zürich).
- Things the web app loads at runtime, which aren't part of this repository
  and have their own terms: MapLibre GL JS (BSD-3-Clause), the Material
  Symbols font (Google Fonts), swisstopo map tiles and the Stadt Zürich open
  data services (WMS/WFS, Planauflagen).
- The plan PDFs and other data fetched by the pipeline, which also aren't in
  the repository.
